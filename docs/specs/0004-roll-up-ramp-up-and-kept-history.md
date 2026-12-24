# 0004: Finest rows win, ramp-up without gaps, attrition history kept, transfer dates saved

Status: Built
<!-- The product owner settled the four rules after the file-by-file check (#148). The details marked
     "chosen" below were filled in while building and are for the owner to confirm. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #148

## Purpose

Four places gave planners a wrong or incomplete picture: a day with interval rows and a daily total
counted twice; agents between two training phases counted as full supply; an attrition upload could
delete the weeks an audit needs; and the dates asked for in the transfer and promotion dialogs were
thrown away.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the figures; the four new roster dates | nothing | as before |
| planner | the same | uploads and rosters of their business areas | as before |
| admin | the same | organisation-wide attrition files | as before |
| API key | n/a | the same uploads, same rules | as before |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Volume, billable and FTE demand rows | uploads, feeds | contacts, hours, FTE | interval, day, week, month (Back Office: from day) | a day with no finer row uses the coarser total |
| Training, nesting, production dates | roster, class | date | any | an unknown later date keeps the phase's own end |
| Nesting productivity %, AHT uplift %, Throughput Train % and Nest % | Settings, per scope | % | `GENERAL_SETTING_RULES` | shipped defaults |
| Attrition rows | upload, feed | per week and business area | as before | a file with no readable row is refused |
| Transfer, return, promotion and stop dates | plan page dialogs, roster file | date | return or stop not before the effective date (dialog) | blank |

## Rules

**Roll-up.** Intervals roll up to their day, days to their week and month. Each day uses its finest
row. A coarser total is spread over its working days as usual, and only the shares of days with no
finer row count (chosen: the share is not enlarged to reach the total). Volume, each billable column
and FTE demand are judged separately, per channel. Volumes and hours are **counts**; FTE is a
**level**. Example: 100 items on each of Monday and Tuesday, and a week total of 1,000: 100 + 100 +
3 × 200 = 800.

**Ramp-up.** A phase lasts until the next known one starts, for a roster agent and a class alike.
After training ends and before nesting starts: nesting, at the first week's productivity. After
nesting ends and before production: nesting, at that week's productivity (past the last value, the
last value). With no nesting: training, no output. Chosen: Throughput Train % and Nest % apply to
planned classes, as before, not to named roster agents, whose drop-outs are terminate dates. Example:
10 agents, nesting 40 % then 60 %, waiting for production in the second week: 6 FTE, not 10.

**Attrition.** A week and business area in the file replaces the same one saved, in the weekly rows
and in the leavers behind them. Everything else is kept, whatever the mode. Only an empty save with
`allow_empty` clears a scope.

**Transfer and promotion dates.** `transfer_date`, `transfer_return_date`, `promotion_date` and
`promotion_stop_date` are saved on the roster row. Return and stop dates are kept only for an interim
or temporary move; a new move replaces the old dates. They were for reference only until spec 0006, where a temporary
move ends on its return or stop date.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | Weeks that straddle a month | rows are compared day by day, so a month total loses only the days that have finer rows | `test_a_week_or_month_total_fills_only_the_days_without_daily_rows` |
| E2 | Day grain | the coarser total keeps its working-day spread | same test |
| E3 | Per-period settings | nesting productivity is read for each day | `test_days_between_phases_use_the_scopes_ramp_up` |
| E4 | Count, level or rate | intervals of FTE are a level and are never compared with a day total as a sum | `test_a_daily_total_beside_intervals_is_no_outlier_and_fte_is_not_summed` |
| E5 | Training or nesting periods | this spec; attrition still starts at production | `test_days_between_phases_use_the_scopes_ramp_up`, `test_perf_equivalence.py` |
| E6 | Rounding | unrounded, as before | — |
| E7 | Comparisons | roster agents and their class give the same supply | `test_days_between_phases_use_the_scopes_ramp_up` |
| E8 | Scope names | a business area in another spelling replaces the same week | `test_replace_keeps_the_weeks_the_file_does_not_name` |
| E8b | Whose data | n/a: unchanged | — |
| E9, E10 | Totals across plans, inherited settings | n/a: unchanged | — |
| E11 | Bad input | a leaver file with no readable date is refused in both modes | `test_appended_leaver_file_keeps_the_stored_leavers` |
| E12, E13, E13b | Big input, expensive work, sign-in | n/a: the caps are unchanged, the checks are linear in rows | — |
| E14 | Who said it | n/a: unchanged; the figures an attrition week had before it was uploaded again are not kept | — |
| E15 | Personal data | viewers see the four dates, as they see leave and terminate dates | `test_viewers_see_the_transfer_dates` |
| E16, E17 | Exports, access over time | n/a: unchanged | — |
| E18 | Words match behaviour | Help, the attrition dialog and the data checks | `test-ux.mjs` |
| E19 | Accessibility | a return or stop date that does not apply is disabled | `test-ux.mjs` |
| E20 | Safe defaults | n/a | — |
| E21 | A total added beside saved detail | saved with a warning that the plan uses the detail | `test_a_total_added_beside_saved_detail_is_reported` |

## Shared rules used

- [x] Scope matching: `app.scope`
- [ ] Plan of record (n/a)
- [x] Settings ranges: `GENERAL_SETTING_RULES`
- [ ] CSV export (n/a)
- [x] Uploads: `fileparse.parse_upload`
- [ ] Heavy calculations (n/a)

## Out of scope

Supply on a return or stop date (spec 0006); keeping the earlier version of an
attrition week that is uploaded again.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: 100 + 100 + 3 × 200 = 800; 10 agents waiting for production give 6 FTE |
| E1–E21: each answered row holds | Pass | Running app: attrition keeps the weeks a file does not name (API and dialog); an unreadable leaver file is refused; a viewer reads the transfer dates and not the name; a total beside detail is reported; the return date is off for a permanent move; the tests named above pass |
| Behaviour not described in the spec | None found |  |
| Help text checked | Pass | Roll-up, days between two phases, attrition and transfers |
