# 0009: Operating days and hours

Status: Built
Owner: product owner
Pull requests: #151

## Purpose

Business areas do not all work round the clock: one Back Office team opens 6 days for 14 hours, another 5 days for 12.
Every figure (requirement, supply, cost, roll-ups, hiring, checks) follows the team's own days and hours, so a planner
can rebuild it in Excel.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the plan figures (no cost) | nothing | their business areas |
| planner | the plan figures and cost | Settings of their business areas | their business areas |
| admin | everything | everything | none |
| API key | as its role | as its role | as its role |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Working days per week (Voice, Chat, Outbound: `workdays_per_week`; Back Office: `bo_workdays_per_week`) | Settings, per scope | days, counted from Monday | 1 to 7 | 5; out of range is refused |
| Open hours per day (Voice, Chat: `open_hours_per_day`; Back Office: `bo_hours_per_day`; Outbound: `ob_hours_per_day`) | Settings, per scope | hours | above 0, at most 24 | 10; 8; 8 |
| Loaded annual cost per FTE | Settings › Cost | plan currency | above 0 | no cost rows |
| Open days per week | Staffing calculator | days | 1 to 7 | 7 |

## Rules

1. **Cost.** One FTE costs annual ÷ 52 a week, spread evenly over the team's working days. Other days cost 0. A closed
   holiday is paid. So a week costs FTE available × weekly cost, and a month costs its own working days.
   Cost is a count: days add up to weeks and months.
2. **Requirement.** A day's work is sized over the open hours, and a week's over the working days.
3. **Roll-ups.** A level of several plans is Σ level × the part of the period's days the plan covers, counted on that
   plan's own working days. A 5-day and a 6-day team that both cover the period both count in full.
4. **Hiring.** A class starting mid-week is paid for the working days left in that week.
5. **Upload checks.** In a file of two weeks or more, a weekday with no rows at all is a closed day, not a gap.
6. **Deflection preview.** The weekly rate is the average over the team's working days.
7. **Staffing calculator.** A forecast shorter than a week is scaled to the open days per week.

Worked example: 480 items of 378 s a working day, Erlang model, 80 % utilisation, 30 % shrinkage, 40 paid hours,
£52,000 a year. Ten agents; one leaves on the Wednesday of week 2.

| | 6 days, 14 hours | 5 days, 12 hours |
|---|---|---|
| Work a day | 480 × 378 ÷ 3,600 = 50.4 h | 50.4 h |
| People needed at once | 50.4 ÷ 14 ÷ 0.8 = 4.5, so 5 | 50.4 ÷ 12 ÷ 0.8 = 5.25, so 6 |
| FTE required | 5 × 14 × 6 ÷ 0.7 ÷ 40 = 15 | 6 × 12 × 5 ÷ 0.7 ÷ 40 = 12.86 |
| FTE available, week 2 | 9 + 2 ÷ 6 = 9.33 | 9 + 2 ÷ 5 = 9.4 |
| Supply Cost, week 2 | £9,333 | £9,400 |
| Supply Cost, a Saturday in week 1 | £1,667 | £0 |

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | Weeks that straddle a month | each month holds the cost of its own working days | `test_a_month_costs_its_own_working_days` |
| E2 | Day grain | a day off costs 0; a past one shows 0, a future one is blank in Actual Cost | `test_a_past_day_off_costs_nothing_rather_than_being_blank` |
| E3 | Per-period settings | the plan uses its first week's working days and says so when they change | unchanged |
| E4 | Count, level or rate | cost is a count, FTE a level | `test_each_operation_uses_its_own_days_and_hours` |
| E5 | Future plans, training | trainees are paid on working days | `test_cost_rows_week_grain_hand_checked` |
| E6 | Rounding | only for display | — |
| E7 | Missing or unknown data | a plan with several channels uses its first channel's days for its averages and cost | unchanged |
| E8 | Locked or approved plans | a locked plan keeps its saved figures; a roll-up reads its working days from Settings | — |
| E9 | Roll-ups with mixed days | each plan over its own working days | `test_a_roll_up_counts_each_plan_over_its_own_days` |
| E10 | Inherited settings | most specific scope wins | unchanged |
| E11 | Bad input | refused by the settings ranges | unchanged |
| E12, E13, E13b | Big input, expensive work, sign-in | n/a: no new upload or calculation | — |
| E14 to E17 | Author, personal data, exports, access | n/a: unchanged | — |
| E18 | Words match behaviour | Help and Settings labels | — |
| E19, E20 | Accessibility, defaults | one labelled number box in the Staffing calculator, default 7 as before | `test_a_short_forecast_is_scaled_to_the_days_the_operation_opens` |
| E21 | Closed holiday | paid | `test_a_closed_holiday_is_paid` |
| E22 | A 6-day team's upload | Sunday is not a gap, a missing Saturday is | `test_an_upload_of_a_six_day_team_has_no_gap_on_sunday` |

## Shared rules used

- [x] Working days: `engine.workdays_of`, `Ctx.level_days`, `Ctx.pay_days`
- [x] Settings ranges
- [ ] Scope matching, plan of record, CSV export, uploads, heavy calculations (unchanged)

## Out of scope

- A working week that does not start on Monday (Sunday to Thursday, say) and days with different hours (a shorter
  Saturday): one number of days and one of hours per team. Interval uploads already carry the real hours.
- Opening time: the interval view starts at the first interval of data, or 08:00 when there is none.
- Desks: Seats Required counts one per person, also where shifts could share them.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: the two teams above and the three reference plans, 136 figures against the hand calculation, none differ |
| E1–E22: each answered row holds | Pass | The tests named above. E8 (locked plans) by reading the code only |
| Behaviour not described in the spec | None found | Whole backend suite: only tests holding the 7-day cost changed |
| Help text checked | Pass | Working days and hours, cost rates and the cost example; Settings and Staffing pages looked at |
