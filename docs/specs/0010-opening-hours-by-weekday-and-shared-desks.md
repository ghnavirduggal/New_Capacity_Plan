# 0010: Opening hours by weekday and shared desks

Status: Built
Owner: product owner
Pull requests: #152

## Purpose

A team can open 14 hours Monday to Friday, 9 on Saturday and not on Sunday, or work Sunday to Thursday. One number of
days and one of hours ([0009](0009-operating-days-and-hours.md)) cannot say that. Shifts also share desks, which Seats
Required ignored. The product owner confirmed both in December 2026; the detail below was filled in while building.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | the plan figures | nothing | their business areas |
| planner | plus Settings | Settings of their business areas | their business areas |
| admin | everything | everything | none |
| API key | as its role | as its role | as its role |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| Opening hours by weekday (`opening_hours`) | Settings, per scope | an opening and a closing time per open weekday | 00:00 to 23:59, at least one day | the numbers of 0009; unreadable is refused |
| People per desk (`people_per_desk`) | Settings, per scope | people | 1 to 10 | 1 |

## Rules

1. **The table replaces the numbers** of working days and open hours, for every channel of its scope. A weekday left out
   is closed. A closing time at or before the opening time is on the next day; 00:00 to 00:00 is 24 hours.
2. **Contacts follow the open hours.** A week's or month's calls, chats or items are shared over the open days in
   proportion to their hours. Each day is then sized over its own hours.
3. **People follow the days.** Supply, paid hours, FTE averages, cost, typed hours and FTE demand count every working day
   the same, as in 0008 and 0009.
4. **Interval view.** Daily volume without interval rows is laid out from the opening time.
5. **Seats Required** (level) = (agents + trainees + team leaders) ÷ people per desk.

Worked example: 14 hours Monday to Friday, 9 on Saturday: 79 hours. 2,528 items of 378 s a week, Erlang model, 80 %
utilisation, 30 % shrinkage, 40 paid hours. 2,528 ÷ 79 = 32 items an hour = 3.36 people busy ÷ 0.8 = 4.2, so 5.
FTE required = 5 × 79 ÷ 0.7 ÷ 40 = 14.11. Items: 448 a weekday, 288 on Saturday. A person's day is 40 ÷ 6 = 6.67 h, so
the Day view needs 15 on a weekday and 9.64 on Saturday. 11 people, two to a desk: 5.5 desks.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1 | Weeks that straddle a month | the month gets the contacts of its own open days | `test_a_shorter_saturday` (day grain) |
| E2 | Day grain | a closed day has no contacts, FTE required or cost | `test_a_sunday_to_thursday_team` |
| E3 | Per-period settings | hours from each week's settings; open days from the plan's first week, with a note when they change | `test_a_shorter_saturday` |
| E4 | Count, level or rate | contacts by hours, people by days | `test_a_level_typed_for_the_week_stays_level` |
| E5 | Future plans, training | unchanged | — |
| E6 | Rounding | only for display | — |
| E7 | Missing or unknown data | work uploaded for a closed day is sized over an average open day | `test_reading_the_table` |
| E8 | Locked or approved plans | a locked plan keeps its saved figures | unchanged |
| E9 | Roll-ups with mixed days | each plan over its own open days | `test_a_roll_up_counts_each_plan_over_its_own_days` |
| E10 | Inherited settings | most specific table wins; a wider table also beats a team's own numbers, as the page says | — |
| E11 | Bad input | refused with the reason, by the page and the API | `test_an_unreadable_table_is_refused` |
| E12, E13, E13b | Big input, expensive work, sign-in | n/a: seven rows at most | — |
| E14 to E17 | Author, personal data, exports, access | n/a: unchanged | — |
| E18 | Words match behaviour | Help and Settings | — |
| E19 | Accessibility | every box has a label with its weekday | — |
| E20 | Defaults | no table and 1 person per desk: figures as before | whole test suite |
| E21 | Past midnight, round the clock | 18:00 to 02:00 is 8 hours | `test_reading_the_table` |
| E22 | Leave and training calendar | placed on the open days | `test_settings_store_the_table_and_the_leave_preview_uses_it` |

## Shared rules used

- [x] Opening hours: `calc/hours.py`
- [x] Settings ranges
- [ ] Scope matching, plan of record, CSV export, uploads, heavy calculations (unchanged)

## Out of scope

The day a week starts on. Weeks run Monday to Sunday everywhere: plans, uploads, roll-ups. A Sunday to Thursday team's
Sunday therefore counts in the week of the Monday before it.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app: 14.11 FTE, 448 and 288 items, 15 and 9.64 FTE a day, 5.5 desks |
| E1–E22: each answered row holds | Pass | The tests named above; the Settings form saved and reloaded in the browser. E10 by reading the code only |
| Behaviour not described in the spec | None found | Whole test suite unchanged with no table set |
| Help text checked | Pass | Help and Settings pages |
