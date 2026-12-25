# 0014: A time limit on database queries

Status: Draft
Owner: product owner
Pull requests: #159

## Purpose

One stuck query held its database connection, and any rows it had locked, for as long as it ran. A few of them could stop
the app for everyone. The product owner asked in December 2026 for a time limit on database queries.

## Users and access

The same for every role and API key. Only whoever runs the deployment can change the limit.

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| `DB_QUERY_SECONDS` | environment of the API and the worker | seconds | 0 to 3600; 0 = no limit | 30; below 0 is 0, above 3600 is 3600 |

## Rules

1. **One statement may run 30 seconds.** Waiting for a lock another save holds counts. The limit is per statement: a page
   that runs many short queries is not affected, and calculation time outside the database does not count.
2. **At the limit the database stops the statement** and the request is undone. The connection is free again. Work a request saves in separate
   steps stays: the Workspace refresh keeps the plan cards it finished.
3. **The person sees** "The database took too long, so this was stopped. Please try again. If it keeps happening, tell your
   administrator.", with "Nothing was saved." when they were saving and that is certain. The answer is a 504, which the browser does not
   repeat by itself.
4. **The log** has one warning line with the request ID and address, never the query or its values.
5. **The worker** has the same limit, except its hourly clean-up of old records, which may take 10 minutes. Installing and
   upgrading the database (`scripts.init_db`) has no limit.

Worked example: with the limit at 30, person A's save holds a plan for 40 seconds. Person B saves the same plan 5 seconds
after A. B's save waits 30 seconds, is stopped, and B is told that nothing was saved. A's save is not affected.

## Edge cases

| # | Question | Answer | Test (`test_db_time_limit.py`) |
|---|---|---|---|
| E1–E10 | Weeks, grains, rounding, scopes, totals, inherited settings | n/a: no figure changes | — |
| E11 | Bad input | not a request field; the setting is kept within 0 to 3600, and text stops the start-up | `test_the_setting_is_read_and_kept_in_range` |
| E12 | Big input | file size caps are unchanged; the largest upload must save well within the limit | checked by hand, see the pull request |
| E13 | Expensive work | a slow query gives its connection back at the limit | `test_a_slow_read_is_stopped_and_the_connection_works_again` |
| E13b | Work before sign-in | unchanged | — |
| E14 | A save stopped half way | everything since the last finished step is undone, and the message does not say "nothing" when a step was kept | `test_a_slow_save_leaves_nothing_behind`, `test_finished_steps_stay_and_the_message_does_not_deny_it` |
| E15 | Personal data | the log line has no query text or values | `test_a_slow_read_is_stopped_and_the_connection_works_again` |
| E16–E17 | Exports, access over time | n/a | — |
| E18 | Words match behaviour | "Nothing was saved." only where something could have been | first two tests |
| E19 | Accessibility | n/a: shown like every other error | — |
| E20 | Safe defaults | on, at 30 seconds, without setting anything | `test_the_setting_is_read_and_kept_in_range` |
| E21 | Waiting for another person's lock | counts towards the limit | `test_waiting_for_a_lock_counts` |
| E22 | The clean-up after a long pause has many rows | it may take 10 minutes, and the limit is back afterwards | `test_the_clean_up_may_take_longer` |

## Shared rules used

None of the listed rules is touched.

## Out of scope

- A limit on a whole request or on a calculation (the calculation queue has its own, `CALC_WAIT_SECONDS`).
- Making slow queries faster, or alerting on them.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| | | |
