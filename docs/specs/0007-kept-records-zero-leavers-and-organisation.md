# 0007: How long records are kept, leavers with 0 FTE, and the organisation's name and logo

Status: Built
<!-- The product owner agreed the three rules on 24 December 2026, after the second file-by-file review. The details
     marked "chosen" were filled in while building and are for the owner to confirm. -->
Owner: product owner (CAP-CONNECT)
Pull requests: #151

## Purpose

Messages, load history and data-quality results were kept for ever. A leaver entered with 0 FTE counted as a whole
person. The menu showed the Barclays name and logo whoever the app was built for.

## Users and access

| Role | Can see | Can change | Scope limits |
|---|---|---|---|
| viewer | their own messages of the last 90 days | nothing | as before |
| planner | the same; data-quality results of their business areas | nothing new | as before |
| admin | the same; 12 months of run history | nothing new | as before |
| API key | n/a | n/a | n/a |

## Inputs

| Input | Source | Unit | Allowed | When missing or out of range |
|---|---|---|---|---|
| FTE of a leaver | leaver file | FTE | number, 0 included | blank or not a number counts as 1 |
| `NEXT_PUBLIC_ORG_NAME` (`ORG_NAME` in a pilot) | web build | text | any | CAP-CONNECT (in a pilot, `TENANT_NAME`) |
| `NEXT_PUBLIC_ORG_LOGO` (`ORG_LOGO` in a pilot) | web build | path | a picture under `frontend/public`, e.g. `/assets/acme.svg` | the Barclays logo for a name starting with Barclays, else the name in text |

## Rules

**Kept records.** Once an hour the worker deletes messages older than 90 days, and feed and API-key run history and
data-quality results older than 12 months. The periods are fixed in the database (migration 031). Chosen: the newest
data-quality result of each dataset and scope always stays, because Data uploads and the alerts show it; and a sent
alert leaves an empty mark for 12 months, so an open alert that has not changed is not sent again after 90 days.
The audit log is not touched.

**Leavers.** A leaver counts as the FTE in the file. Example: three leavers of one week with FTE 1, 0 and blank are
1 + 0 + 1 = 2 FTE. Weekly attrition saved earlier changes only when its file is uploaded again.

**Organisation.** The name is the organisation and business entity a new plan opens with, and the name in the menu.
With nothing set it is CAP-CONNECT.
Barclays' pictures are never shown under another organisation's name.

## Edge cases

| # | Question | Answer | Test |
|---|---|---|---|
| E1–E3, E5, E7 | Months, days, periods, future plans, comparisons | n/a: unchanged | — |
| E4, E6 | Level or count, rounding | FTE are added up, unrounded | `test_a_leaver_with_no_fte_left_counts_as_nothing` |
| E8, E8b | Scope names, whose data | every tenant's old records go | `test_old_records_are_deleted` |
| E9, E10 | Totals, inherited settings | n/a: unchanged | — |
| E11 | Bad input | an FTE that is not a number counts as 1, as before; a blank name or logo is as if not set | `test_a_leaver_with_no_fte_left_counts_as_nothing`, `test-ux.mjs` |
| E12, E13 | Big input, expensive work | the clean-up runs once an hour in the worker, never in a request | `test_a_failed_clean_up_does_not_stop_the_worker` |
| E13b | Sign-in | the clean-up takes no argument, so it cannot be made to delete newer records | `test_old_records_are_deleted` |
| E14 | Who said it | the audit log keeps every change; deleting old records is in the worker's log | — |
| E15 | Personal data | a message's text goes after 90 days | `test_old_records_are_deleted` |
| E16, E17 | Exports, access over time | n/a: unchanged | — |
| E18 | Words match behaviour | Help says how long records are kept | — |
| E19 | Accessibility | the logo's text is the organisation's name | `test-ux.mjs` |
| E20 | Safe defaults | nothing set: CAP-CONNECT | `test-ux.mjs` |

## Shared rules used

- [ ] Scope matching (n/a)
- [ ] Plan of record (n/a)
- [ ] Settings ranges (n/a: build-time values)
- [ ] CSV export (n/a)
- [ ] Uploads (n/a)
- [ ] Heavy calculations (n/a)

## Out of scope

Changing the periods or the organisation on a page; an install that runs no worker deletes nothing.

## Review

| Item | Result | Evidence (test, screenshot or request) |
|---|---|---|
| Rules: worked example reproduced in the app | Pass | Running app, 24 Dec 2026: leavers with FTE 1, 0 and blank are 2 FTE; the worker deleted messages of 91 days, runs of 370 days and older data-quality results, and kept messages of 89 days, runs of 360 days and the newest result of each dataset; a sent alert left an empty mark |
| E1–E20: each answered row holds | Pass | Running app: an FTE that is not a number counts as 1; viewers have their own messages only and no run history; the audit log is untouched and the app's role cannot delete it. Four builds (nothing set, Barclays UK, another name, a name and a logo): menu, tab icon and new-plan form. The tests named above pass |
| Behaviour not described in the spec | None found | |
| Help text checked | Pass | How long records are kept; a leaver's FTE |
