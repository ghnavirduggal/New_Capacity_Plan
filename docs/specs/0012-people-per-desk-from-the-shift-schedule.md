# 0012: People per desk worked out from the shift schedule

Status: Built
Owner: product owner
Pull requests: #152

## Purpose

People per desk ([0010](0010-opening-hours-by-weekday-and-shared-desks.md)) is hard to know by heart. The shift schedule
already says who is on site when, so the app suggests the number and shows the working. The planner decides. The product
owner asked for it in December 2026.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the suggestion: counts, no names | nothing | their business areas |
| planner | the suggestion | People per desk, by saving Settings | their business areas |
| admin | everything | everything | none |
| API key | as its role | as its role | as its role |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Shift schedule | Data uploads | a shift per person and day | as in the interval view | no suggestion, and where to upload it |
| Team | Settings › Scope | business area, sub business area, channel, optional site | required | the page asks for it |
| Working from home | typed, not saved | % of the people on shift | 0 to 95 | 0 |
| Spare desks | typed, not saved | % on top | 0 to 100 | 5 |

## Rules

1. **Whose shifts.** The rows the team's plans use in the interval view, over the last 28 days the schedule holds for it.
2. **Most on shift** (level), per site: the largest number of different people on shift at one moment.
3. **Desks** per site = most on shift × (1 − home %) × (1 + spare %), rounded up. The team's desks are the sites added up.
4. **People** = everyone with an entry in those days, on leave too, because the plan's headcount includes them.
5. **Suggestion** = people ÷ desks, rounded down to one decimal, from 1 to 10. Nothing is saved: **Use** fills the box and
   Save keeps it.

Worked example: 3 people on 08:00-16:00, 2 on 14:00-22:00, 1 on leave, nobody at home, no spare desks. From 14:00 to
16:00 there are 5 on shift, so 5 desks. 6 ÷ 5 = 1.2 people per desk.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 to E5 | Months, grains, per-period settings, future plans | n/a: one number from one schedule | — |
| E6 | Rounding | desks up, the suggestion down, so desks never come out short | `test_home_working_and_spare_desks` |
| E7 | Same basis | people and desks from the same rows and days | `test_the_overlap_of_two_shifts_needs_a_desk_each` |
| E8, E8b | Names and whose data | the team's rows by the interval view's rule; other areas' are left out | `test_the_endpoint_counts_only_the_teams_people` |
| E9 | Totals across plans | n/a: no plan is read | — |
| E10 | Inherited settings | saving works as for any setting | — |
| E11 | Bad input | refused | `test_the_endpoint_counts_only_the_teams_people` |
| E12, E13, E13b | Big input, expensive work, sign-in | the schedule's own cap; read in the fair read lane, after sign-in | — |
| E14, E16, E17 | Author, exports, access over time | n/a: nothing saved or exported | — |
| E15 | Personal data | counts only | `test_the_endpoint_counts_only_the_teams_people` |
| E18 | Words match behaviour | Help and Settings | — |
| E19 | Accessibility | labelled boxes, the answer is announced | — |
| E20 | Defaults | the setting stays 1 until someone saves another | — |
| E21 | Shifts that meet | one ends as the other starts: one desk | `test_shifts_that_meet_share_the_desk` |
| E22 | Past midnight | meets the next morning's shift | `test_a_night_shift_meets_the_next_mornings` |
| E23 | Several sites | counted apart, desks added up | `test_each_site_has_its_own_desks` |
| E24 | Split shifts, people who left | one person once; only the last 28 days | `test_people_are_counted_once_and_old_weeks_not_at_all` |
| E25 | Entries that are no shift | leave and words are ignored; ones with numbers are counted and reported | the same test |

## Shared rules used

- [x] Scope matching: `schedule_rows_for`, `visible_rows`
- [x] Reading a shift: the interval view's `_shift_minutes`
- [ ] Plan of record, CSV export, uploads (unchanged)

## Out of scope

- Teams that share a room: each team is worked out by itself, so together they may need fewer desks.
- Home working per person, which the schedule does not hold.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: 5 desks, 14:00 to 16:00, 1.2 suggested, used and saved |
| E1–E25: each answered row holds | Pass | The tests named above. E12 and E13 by reading the code only |
| Behaviour not described in the spec | None found | Settings page checked in the browser |
| Help text checked | Pass | Help and Settings pages |
